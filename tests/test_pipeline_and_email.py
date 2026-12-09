"""End-to-end mocked pipeline, credit estimation, and email formatting tests."""

from __future__ import annotations

import html
import io
import smtplib
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from config import AppConfig, DEFAULT_RECIPIENT_EMAIL, ORIGIN_BATCHES, DESTINATION_BATCHES, get_search_dates, load_config
from deal_processor import extract_booking_options, extract_qualifying_itineraries
from main import main as cli_main
from models import BookingOption, FlightDeal, SourceType, TAG_TRUSTED_OTA
from notifier import EmailNotifier, build_subject, render_email_html, render_email_text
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

        # Case 1: Direct only (Austrian €289 + €50 bag = €339 incl. bag)
        direct_only_deal = FlightDeal(
            itinerary=vie,
            booking_options=[options[0]],
            google_flights_url=gf_url,
        )
        self.assertEqual(
            build_subject(direct_only_deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €339 incl. bag | Aug 3, 2027 (Direct)",
        )

        # Case 2: Direct + cheaper OTA -> (Direct & OTA) with best total €324 incl. bag
        both_deal = FlightDeal(
            itinerary=vie,
            booking_options=options,
            google_flights_url=gf_url,
            previous_alerted_price=340.0,
        )
        self.assertEqual(
            build_subject(both_deal),
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €324 incl. bag | Aug 3, 2027 (Direct & OTA)",
        )

        # Case 3: OTA only with unknown bag fee -> (+ bag fee)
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
            "[FLIGHT DEAL] Vienna (VIE) -> Bangkok (BKK) | €295 (+ bag fee) | Aug 3, 2027 (OTA)",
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
            self.assertIn("Checked Luggage", body)
            self.assertIn("Estimated Total with 1 Checked Bag", body)
            self.assertIn("€324 incl. bag", body)
            self.assertIn("€339 incl. bag", body)
            self.assertIn("Book Ticket Here", body)
            self.assertIn("Direct from Airline (Recommended)", body)
            self.assertIn("Trusted Third-Party Site (OTA)", body)

        self.assertIn(gf_url or "", text_body)
        self.assertIn(html.escape(gf_url or "", quote=True), html_body)

        # Verify dynamic strings are escaped in HTML and unknown-bag warning is shown
        escaped_html = render_email_html(ota_only_deal)
        self.assertNotIn("<script>alert(1)</script>", escaped_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", escaped_html)
        self.assertIn("Checked bag fee not listed", escaped_html)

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
            # Keep only VIE (€289) and FRA (€380) & MUC (€450) in Step 1 so only 1 token qualifies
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

            # 2. Successful SMTP send: persists €324 total (€279 base + €45 checked bag)
            client2 = MockSerpApiClient(
                step1_by_query={query_key: step1_payload},
                step2_by_token={"tok_vie_bkk_289": clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)},
            )
            ok_notifier = MockNotifier(should_fail=False)
            ok_summary = run_flight_check(config, client2, store, ok_notifier)
            self.assertEqual(ok_summary.alerts_sent, 1)
            self.assertEqual(ok_summary.alerts_failed, 0)
            self.assertEqual(len(ok_notifier.sent_deals), 1)
            self.assertEqual(ok_notifier.sent_deals[0].best_price, 324.0)

            itins = extract_qualifying_itineraries(step1_payload, "2027-08-03")
            vie_key = build_itinerary_key(itins[0])
            reloaded_store = SeenDealsStore(seen_path)
            self.assertEqual(reloaded_store.get_previous_price(vie_key), 324.0)
            rec = reloaded_store.get_record(vie_key) or {}
            self.assertEqual(rec.get("last_alerted_base_price"), 279.0)
            self.assertEqual(rec.get("last_checked_bag_fee"), 45.0)
            self.assertEqual(rec.get("last_discovery_price"), 289.0)

            # 3. Re-run with small drop (€289 -> €281, only €8 drop): pre-Step-2 dedup skips Step 2!
            smaller_drop_step1 = clone_fixture(step1_payload)
            smaller_drop_step1["best_flights"][0]["price"] = 281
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

            # 4. Re-run where Step 1 dropped €25 via untrusted Gotogate (€264), while Expedia.de
            #    drops only €4 total (€275 + €45 = €320 vs €324): post-Step-2 dedup suppresses alert!
            untrusted_drop_step1 = clone_fixture(step1_payload)
            untrusted_drop_step1["best_flights"][0]["price"] = 264
            step2_only_4_drop = clone_fixture(STEP2_BOOKING_DIRECT_AND_OTA)
            step2_only_4_drop["booking_options"][1]["together"]["price"] = 275  # €275 + €45 = €320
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

    def test_email_notifier_uses_smtp_ssl_465_and_sanitizes_password(self) -> None:
        notifier = EmailNotifier(
            gmail_user="  sender@gmail.com  ",
            gmail_app_password=" 'abcd efgh\nijkl mnop' ",
            recipient_email="dest@gmail.com",
            smtp_port=465,
            max_retries=1,
            retry_backoff_seconds=0.0,
        )
        self.assertEqual(notifier.gmail_user, "sender@gmail.com")
        self.assertEqual(notifier.gmail_app_password, "abcdefghijklmnop")

        mock_conn = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_conn

        with patch("notifier.smtplib.SMTP_SSL", return_value=mock_ctx) as ssl_cls, patch(
            "notifier.smtplib.SMTP"
        ) as smtp_cls:
            notifier.send_test_email()

        ssl_cls.assert_called_once()
        self.assertEqual(ssl_cls.call_args.args[:2], ("smtp.gmail.com", 465))
        smtp_cls.assert_not_called()
        mock_conn.ehlo.assert_called_once()
        mock_conn.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        mock_conn.send_message.assert_called_once()

    def test_email_notifier_falls_back_from_465_to_587_starttls_on_disconnect(self) -> None:
        notifier = EmailNotifier(
            gmail_user="sender@gmail.com",
            gmail_app_password="abcd efgh ijkl mnop",
            recipient_email="dest@gmail.com",
            smtp_port=465,
            max_retries=1,
            retry_backoff_seconds=0.0,
        )
        mock_587_conn = MagicMock()
        mock_587_ctx = MagicMock()
        mock_587_ctx.__enter__.return_value = mock_587_conn

        with patch(
            "notifier.smtplib.SMTP_SSL",
            side_effect=smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
        ) as ssl_cls, patch("notifier.smtplib.SMTP", return_value=mock_587_ctx) as smtp_cls:
            notifier.send_test_email()

        ssl_cls.assert_called_once()
        smtp_cls.assert_called_once()
        self.assertEqual(smtp_cls.call_args.args[:2], ("smtp.gmail.com", 587))
        mock_587_conn.starttls.assert_called_once()
        mock_587_conn.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        mock_587_conn.send_message.assert_called_once()

    def test_cli_test_email_sends_without_serpapi_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            seen_path = Path(tmpdir) / "seen.json"
            with patch.dict(
                "os.environ",
                {
                    "GMAIL_USER": "sender@gmail.com",
                    "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop",
                },
                clear=True,
            ), patch("main.EmailNotifier.send_test_email") as mock_send:
                rc = cli_main(["--test-email", "--seen-file", str(seen_path)])

        self.assertEqual(rc, 0)
        mock_send.assert_called_once()

    def test_email_notifier_surfaces_535_auth_error_instead_of_disconnect_on_second_auth(self) -> None:
        notifier = EmailNotifier(
            gmail_user="sender@gmail.com",
            gmail_app_password="abcd efgh ijkl mnop",
            recipient_email="dest@gmail.com",
            smtp_port=465,
            max_retries=2,
            retry_backoff_seconds=0.0,
        )
        mock_conn = MagicMock()
        mock_conn.esmtp_features = {"auth": "LOGIN PLAIN XOAUTH2"}
        mock_conn.auth.side_effect = [
            smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"),
            smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
        ]
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_conn

        with patch("notifier.smtplib.SMTP_SSL", return_value=mock_ctx), patch(
            "notifier.smtplib.SMTP"
        ) as smtp_cls:
            with self.assertRaises(smtplib.SMTPAuthenticationError) as ctx:
                notifier.send_test_email()

        self.assertEqual(ctx.exception.smtp_code, 535)
        mock_conn.auth.assert_called_once()
        self.assertEqual(mock_conn.auth.call_args.args[0], "PLAIN")
        smtp_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
