"""Email formatting and Gmail SMTP delivery for flight deal alerts."""

from __future__ import annotations

import html
import logging
import smtplib
import ssl
import time
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

from config import SMTP_HOST, SMTP_PORT, get_airport_city
from models import BookingOption, FlightDeal, SourceType

logger = logging.getLogger(__name__)

_MONTH_ABBR = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def format_date_human(iso_date: str) -> str:
    """Format '2027-08-03' as 'Aug 3, 2027' without platform-specific strftime flags."""
    parsed = date.fromisoformat(iso_date.strip())
    return f"{_MONTH_ABBR[parsed.month]} {parsed.day}, {parsed.year}"


def format_price_eur(price: float) -> str:
    """Format EUR price cleanly without redundant '.00' decimals."""
    if abs(price - round(price)) < 1e-6:
        return f"€{int(round(price))}"
    return f"€{price:.2f}"


def format_duration(minutes: int | None) -> str:
    """Format duration in minutes as '13h 45m'."""
    if minutes is None or minutes < 0:
        return "N/A"
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


def format_option_total_display(opt: BookingOption) -> str:
    """Format an option's total price string with checked bag qualifier."""
    if opt.checked_bag_fee is not None:
        return f"{format_price_eur(opt.total_price_with_bag)} incl. bag"
    return f"{format_price_eur(opt.price)} (+ bag fee)"


def format_checked_luggage_line(opt: BookingOption) -> str:
    """Format base fare, checked bag status/fee, and estimated total with 1 checked bag."""
    base_str = format_price_eur(opt.price)
    if opt.checked_bag_included is True:
        return (
            f"Base ticket: {base_str} | Bag: Included (€0) — {opt.checked_bag_label} | "
            f"Estimated Total with 1 Checked Bag: {format_price_eur(opt.total_price_with_bag)}"
        )
    if opt.checked_bag_included is False and opt.checked_bag_fee is not None:
        return (
            f"Base ticket: {base_str} | Bag: {opt.checked_bag_label} | "
            f"Estimated Total with 1 Checked Bag: {format_price_eur(opt.total_price_with_bag)}"
        )
    return (
        f"Base ticket: {base_str} | Bag: {opt.checked_bag_label} | "
        f"Estimated Total with 1 Checked Bag: {base_str} (+ bag fee)"
    )


def build_subject(deal: FlightDeal) -> str:
    """Build clean subject line showing total price incl. 1 checked bag or (+ bag fee)."""
    itin = deal.itinerary
    origin_city = get_airport_city(itin.origin_code, itin.origin_name)
    dest_city = get_airport_city(itin.dest_code, itin.dest_name)
    price_str = format_option_total_display(deal.best_option)
    date_str = format_date_human(itin.date)
    source_label = deal.subject_source_label
    return (
        f"[FLIGHT DEAL] {origin_city} ({itin.origin_code}) -> "
        f"{dest_city} ({itin.dest_code}) | {price_str} | {date_str} ({source_label})"
    )


def _layover_summary_lines(deal: FlightDeal) -> list[str]:
    itin = deal.itinerary
    if not itin.layovers:
        return ["Nonstop"]
    lines: list[str] = []
    for lay in itin.layovers:
        dur = format_duration(lay.duration_minutes)
        name = lay.airport_name or get_airport_city(lay.airport_id)
        overnight_tag = " (Overnight)" if lay.overnight else ""
        lines.append(f"{lay.airport_id} ({name}) - {dur}{overnight_tag}")
    return lines


def render_email_text(deal: FlightDeal) -> str:
    """Render plain-text fallback body for a flight deal alert."""
    itin = deal.itinerary
    origin_city = get_airport_city(itin.origin_code, itin.origin_name)
    dest_city = get_airport_city(itin.dest_code, itin.dest_name)
    airlines_str = ", ".join(itin.airlines) if itin.airlines else "See itinerary"
    stops_count = max(0, len(itin.segments) - 1)
    stops_label = "Nonstop" if stops_count == 0 else f"{stops_count} stop{'s' if stops_count > 1 else ''}"
    layovers_text = "; ".join(_layover_summary_lines(deal))
    best_opt = deal.best_option
    best_price_display = format_option_total_display(best_opt)

    lines: list[str] = [
        f"FLIGHT DEAL ALERT: {origin_city} ({itin.origin_code}) -> {dest_city} ({itin.dest_code})",
        f"Date: {format_date_human(itin.date)} ({itin.date})",
        f"Best Qualifying Price: {best_price_display} ({deal.subject_source_label})",
        f"Checked Luggage ({best_opt.provider}): {format_checked_luggage_line(best_opt)}",
    ]

    if deal.previous_alerted_price is not None:
        drop_amount = deal.previous_alerted_price - deal.best_price
        lines.append(
            f"Price Drop: Down {format_price_eur(drop_amount)} from previously alerted {format_price_eur(deal.previous_alerted_price)}"
        )

    lines.extend(
        [
            "",
            "--- ITINERARY SUMMARY ---",
            f"Departure: {itin.departure_time} from {itin.origin_code} ({itin.origin_name or origin_city})",
            f"Arrival:   {itin.arrival_time} at {itin.dest_code} ({itin.dest_name or dest_city})",
            f"Duration:  {format_duration(itin.total_duration_minutes)} ({stops_label})",
            f"Layovers:  {layovers_text}",
            f"Airlines:  {airlines_str}",
            "",
            "Flight Segments:",
        ]
    )

    for idx, seg in enumerate(itin.segments, start=1):
        seg_dur = format_duration(seg.duration_minutes)
        seg_line = (
            f"  {idx}. {seg.airline} {seg.flight_number}: "
            f"{seg.departure_airport_id} ({seg.departure_time}) -> "
            f"{seg.arrival_airport_id} ({seg.arrival_time}) [{seg_dur}]"
        )
        if seg.overnight:
            seg_line += " [Overnight]"
        lines.append(seg_line)

    lines.extend(["", "--- BOOKING OPTIONS (DIRECT AIRLINE PRIORITIZED) ---"])

    for idx, opt in enumerate(deal.booking_options, start=1):
        baggage_str = ", ".join(opt.baggage_info) if opt.baggage_info else "Check provider baggage terms"
        lines.append(f"{idx}. {opt.provider} — {format_option_total_display(opt)}")
        lines.append(f"   Type: {opt.source_tag}")
        if opt.option_title:
            lines.append(f"   Fare: {opt.option_title}")
        lines.append(f"   Checked Luggage: {format_checked_luggage_line(opt)}")
        lines.append(f"   Baggage: {baggage_str}")
        if opt.primary_url:
            if opt.requires_post:
                lines.append(
                    f"   Book Ticket Here (via Google Flights): {opt.primary_url}"
                )
            else:
                lines.append(f"   Book Ticket Here: {opt.primary_url}")
        if opt.fallback_url and opt.fallback_url != opt.primary_url:
            lines.append(f"   Google Flights Backup: {opt.fallback_url}")
        if opt.booking_phone:
            lines.append(f"   Booking Phone: {opt.booking_phone}")

    if deal.google_flights_url:
        lines.extend(["", f"Google Flights Search Link: {deal.google_flights_url}"])

    return "\n".join(lines)


def _render_booking_option_html(opt: BookingOption) -> str:
    is_direct = opt.source_type == SourceType.DIRECT_AIRLINE
    border_color = "#15803d" if is_direct else "#d97706"
    badge_bg = "#dcfce7" if is_direct else "#fef3c7"
    badge_fg = "#166534" if is_direct else "#92400e"
    btn_bg = "#15803d" if is_direct else "#b45309"

    provider_html = html.escape(opt.provider)
    price_html = html.escape(format_option_total_display(opt))
    tag_html = html.escape(opt.source_tag)
    checked_luggage_html = html.escape(format_checked_luggage_line(opt))
    baggage_html = html.escape(
        ", ".join(opt.baggage_info) if opt.baggage_info else "Verify baggage allowance on booking page"
    )

    fare_row = ""
    if opt.option_title:
        fare_row = (
            f'<div style="font-size:13px;color:#475569;margin-top:4px;">'
            f"<strong>Fare class:</strong> {html.escape(opt.option_title)}</div>"
        )

    caution_banner = ""
    if not is_direct:
        caution_banner = (
            '<div style="margin-top:8px;padding:8px 10px;background-color:#fffbeb;'
            'border:1px solid #fde68a;border-radius:6px;font-size:12px;color:#92400e;">'
            "Third-party OTA warning: Confirm carry-on/checked baggage fees, seat rules, "
            "and refund/change policies before entering payment details."
            "</div>"
        )

    unknown_bag_warning = ""
    if opt.checked_bag_fee is None:
        unknown_bag_warning = (
            '<div style="margin-top:8px;padding:8px 10px;background-color:#fff7ed;'
            'border:1px solid #fed7aa;border-radius:6px;font-size:12px;color:#9a3412;">'
            "Checked bag fee was not listed by Google Flights for this option — "
            "verify the 1st checked bag fee on the booking page before paying."
            "</div>"
        )

    post_note = ""
    if opt.requires_post:
        post_note = (
            '<div style="font-size:12px;color:#64748b;margin-top:6px;">'
            "Direct provider link uses a POST form redirect; button opens Google Flights directly so you can click through safely."
            "</div>"
        )

    buttons_html = ""
    if opt.primary_url:
        safe_primary = html.escape(opt.primary_url, quote=True)
        buttons_html += (
            f'<a href="{safe_primary}" style="display:inline-block;margin-top:10px;margin-right:8px;'
            f"padding:10px 16px;background-color:{btn_bg};color:#ffffff;text-decoration:none;"
            f'border-radius:6px;font-weight:bold;font-size:14px;">Book Ticket Here</a>'
        )
    if opt.fallback_url and opt.fallback_url != opt.primary_url:
        safe_fallback = html.escape(opt.fallback_url, quote=True)
        buttons_html += (
            f'<a href="{safe_fallback}" style="display:inline-block;margin-top:10px;'
            f"padding:10px 14px;background-color:#f1f5f9;color:#0f172a;text-decoration:none;"
            f'border:1px solid #cbd5e1;border-radius:6px;font-size:13px;">Google Flights Backup</a>'
        )

    phone_row = ""
    if opt.booking_phone:
        phone_row = (
            f'<div style="font-size:12px;color:#475569;margin-top:6px;">'
            f"Phone booking: {html.escape(opt.booking_phone)}</div>"
        )

    return (
        f'<div style="border:1px solid #e2e8f0;border-left:5px solid {border_color};'
        f'border-radius:8px;padding:14px;margin-bottom:12px;background-color:#ffffff;">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;">'
        f'<span style="font-size:17px;font-weight:bold;color:#0f172a;">{provider_html}</span>'
        f'<span style="font-size:20px;font-weight:bold;color:{border_color};margin-left:12px;">{price_html}</span>'
        f"</div>"
        f'<div style="margin-top:6px;">'
        f'<span style="display:inline-block;padding:3px 8px;border-radius:4px;'
        f'background-color:{badge_bg};color:{badge_fg};font-size:12px;font-weight:bold;">'
        f"{tag_html}</span></div>"
        f"{fare_row}"
        f'<div style="font-size:13px;color:#0f172a;margin-top:6px;">'
        f"<strong>Checked Luggage:</strong> {checked_luggage_html}</div>"
        f'<div style="font-size:13px;color:#334155;margin-top:4px;">'
        f"<strong>Baggage details:</strong> {baggage_html}</div>"
        f"{unknown_bag_warning}"
        f"{caution_banner}"
        f"{post_note}"
        f"{buttons_html}"
        f"{phone_row}"
        f"</div>"
    )


def render_email_html(deal: FlightDeal) -> str:
    """Render clean, responsive inline-CSS HTML email body for a flight deal."""
    itin = deal.itinerary
    origin_city = get_airport_city(itin.origin_code, itin.origin_name)
    dest_city = get_airport_city(itin.dest_code, itin.dest_name)
    stops_count = max(0, len(itin.segments) - 1)
    stops_label = "Nonstop" if stops_count == 0 else f"{stops_count} stop{'s' if stops_count > 1 else ''}"
    airlines_str = ", ".join(itin.airlines) if itin.airlines else "See itinerary"
    layovers_html = "<br>".join(html.escape(line) for line in _layover_summary_lines(deal))
    best_opt = deal.best_option
    best_price_display = format_option_total_display(best_opt)
    best_luggage_html = html.escape(format_checked_luggage_line(best_opt))

    price_drop_html = ""
    if deal.previous_alerted_price is not None:
        drop = deal.previous_alerted_price - deal.best_price
        price_drop_html = (
            f'<div style="margin-top:10px;padding:8px 12px;background-color:#ecfdf5;'
            f'border:1px solid #a7f3d0;border-radius:6px;color:#065f46;font-size:13px;font-weight:bold;">'
            f"Price Drop Alert: Down {html.escape(format_price_eur(drop))} "
            f"(previously {html.escape(format_price_eur(deal.previous_alerted_price))})</div>"
        )

    segments_rows = []
    for seg in itin.segments:
        overnight_badge = (
            ' <span style="color:#b45309;font-size:12px;">(Overnight)</span>'
            if seg.overnight
            else ""
        )
        segments_rows.append(
            f'<tr>'
            f'<td style="padding:8px;border-bottom:1px solid #e2e8f0;font-size:13px;">'
            f"<strong>{html.escape(seg.airline)} {html.escape(seg.flight_number)}</strong></td>"
            f'<td style="padding:8px;border-bottom:1px solid #e2e8f0;font-size:13px;">'
            f"{html.escape(seg.departure_airport_id)} {html.escape(seg.departure_time)} &rarr; "
            f"{html.escape(seg.arrival_airport_id)} {html.escape(seg.arrival_time)}{overnight_badge}</td>"
            f'<td style="padding:8px;border-bottom:1px solid #e2e8f0;font-size:13px;text-align:right;">'
            f"{html.escape(format_duration(seg.duration_minutes))}</td>"
            f"</tr>"
        )
    segments_table_html = "".join(segments_rows)

    options_html = "".join(_render_booking_option_html(opt) for opt in deal.booking_options)

    backup_footer = ""
    if deal.google_flights_url:
        safe_gf = html.escape(deal.google_flights_url, quote=True)
        backup_footer = (
            f'<div style="margin-top:16px;text-align:center;">'
            f'<a href="{safe_gf}" style="color:#0284c7;font-size:13px;text-decoration:underline;">'
            f"View Full Itinerary on Google Flights</a></div>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:16px;background-color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:640px;margin:0 auto;background-color:#ffffff;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;">
    <div style="background-color:#0f172a;color:#ffffff;padding:20px 24px;">
      <div style="font-size:12px;letter-spacing:0.06em;text-transform:uppercase;color:#94a3b8;">One-Way Flight Deal Alert</div>
      <h1 style="margin:6px 0 4px 0;font-size:22px;line-height:1.3;">
        {html.escape(origin_city)} ({html.escape(itin.origin_code)}) &rarr; {html.escape(dest_city)} ({html.escape(itin.dest_code)})
      </h1>
      <div style="font-size:15px;color:#e2e8f0;">
        {html.escape(format_date_human(itin.date))} &bull; From <strong style="color:#4ade80;">{html.escape(best_price_display)}</strong> ({html.escape(deal.subject_source_label)})
      </div>
    </div>

    <div style="padding:20px 24px;">
      {price_drop_html}

      <table style="width:100%;border-collapse:collapse;margin-top:12px;margin-bottom:18px;background-color:#f8fafc;border-radius:8px;">
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;"><strong>Departure</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{html.escape(itin.departure_time)} &mdash; {html.escape(itin.origin_code)} ({html.escape(itin.origin_name or origin_city)})</td>
        </tr>
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;"><strong>Arrival</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{html.escape(itin.arrival_time)} &mdash; {html.escape(itin.dest_code)} ({html.escape(itin.dest_name or dest_city)})</td>
        </tr>
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;"><strong>Total Duration</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{html.escape(format_duration(itin.total_duration_minutes))} ({html.escape(stops_label)})</td>
        </tr>
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;vertical-align:top;"><strong>Layovers</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{layovers_html}</td>
        </tr>
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;"><strong>Airline(s)</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{html.escape(airlines_str)}</td>
        </tr>
        <tr>
          <td style="padding:10px 12px;font-size:13px;color:#475569;vertical-align:top;"><strong>Checked Luggage</strong></td>
          <td style="padding:10px 12px;font-size:13px;">{best_luggage_html}</td>
        </tr>
      </table>

      <h2 style="font-size:15px;margin:0 0 8px 0;color:#0f172a;">Flight Segments</h2>
      <table style="width:100%;border-collapse:collapse;margin-bottom:20px;">
        {segments_table_html}
      </table>

      <h2 style="font-size:15px;margin:0 0 10px 0;color:#0f172a;">Verified Booking Options</h2>
      {options_html}
      {backup_footer}
    </div>
  </div>
</body>
</html>
"""


class EmailNotifier:
    """Send HTML + plain-text flight deal emails via Gmail SMTP (SSL 465 / STARTTLS 587)."""

    def __init__(
        self,
        gmail_user: str,
        gmail_app_password: str,
        recipient_email: str,
        smtp_host: str = SMTP_HOST,
        smtp_port: int = SMTP_PORT,
        timeout_seconds: int = 30,
        max_retries: int = 2,
        retry_backoff_seconds: float = 1.5,
    ) -> None:
        self.gmail_user = gmail_user.strip().strip("'\"")
        self.gmail_app_password = "".join(gmail_app_password.strip().strip("'\"").split())
        self.recipient_email = recipient_email.strip().strip("'\"")
        self.smtp_host = smtp_host.strip()
        self.smtp_port = int(smtp_port)
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(1, max_retries)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)

    def _transport_candidates(self) -> list[tuple[int, bool]]:
        if self.smtp_port == 465:
            return [(465, True), (587, False)]
        if self.smtp_port == 587:
            return [(587, False), (465, True)]
        return [(self.smtp_port, False)]

    def build_message(self, deal: FlightDeal) -> MIMEMultipart:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = build_subject(deal)
        msg["From"] = f"Flight Deal Tracker <{self.gmail_user}>"
        msg["To"] = self.recipient_email
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid()

        text_body = render_email_text(deal)
        html_body = render_email_html(deal)
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        return msg

    def _authenticate(self, smtp: smtplib.SMTP) -> None:
        """Authenticate without masking Gmail 534/535 errors behind a second-AUTH disconnect."""
        esmtp_features = getattr(smtp, "esmtp_features", None)
        if not (isinstance(esmtp_features, dict) and "auth" in esmtp_features):
            smtp.login(self.gmail_user, self.gmail_app_password)
            return

        advertised = str(esmtp_features["auth"]).upper().split()
        authlist = [m for m in ("CRAM-MD5", "PLAIN", "LOGIN") if m in advertised]
        if not authlist:
            raise smtplib.SMTPException("No suitable authentication method found.")

        smtp.user, smtp.password = self.gmail_user, self.gmail_app_password
        last_auth_error: smtplib.SMTPAuthenticationError | None = None

        for authmethod in authlist:
            method_name = "auth_" + authmethod.lower().replace("-", "_")
            try:
                code, _resp = smtp.auth(
                    authmethod,
                    getattr(smtp, method_name),
                    initial_response_ok=True,
                )
                if code in (235, 503):
                    return
            except smtplib.SMTPAuthenticationError as exc:
                last_auth_error = exc
                if exc.smtp_code in (534, 535):
                    raise
            except smtplib.SMTPServerDisconnected:
                if last_auth_error is not None:
                    raise last_auth_error
                raise

        if last_auth_error is not None:
            raise last_auth_error

    def _send_via_transport(self, msg: MIMEMultipart, port: int, use_ssl: bool) -> None:
        context = ssl.create_default_context()
        stage = "connect"
        try:
            if use_ssl:
                with smtplib.SMTP_SSL(
                    self.smtp_host,
                    port,
                    local_hostname="localhost",
                    timeout=self.timeout_seconds,
                    context=context,
                ) as smtp:
                    stage = "ehlo"
                    smtp.ehlo()
                    stage = "login"
                    self._authenticate(smtp)
                    stage = "send_message"
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(
                    self.smtp_host,
                    port,
                    local_hostname="localhost",
                    timeout=self.timeout_seconds,
                ) as smtp:
                    stage = "ehlo"
                    smtp.ehlo()
                    stage = "starttls"
                    smtp.starttls(context=context)
                    stage = "ehlo_tls"
                    smtp.ehlo()
                    stage = "login"
                    self._authenticate(smtp)
                    stage = "send_message"
                    smtp.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            raise
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            mode = "SMTP_SSL" if use_ssl else "STARTTLS"
            raise smtplib.SMTPException(
                f"{mode} {self.smtp_host}:{port} failed at stage={stage}: {type(exc).__name__}: {exc}"
            ) from exc

    def _send_mime_message(self, msg: MIMEMultipart) -> None:
        if not self.gmail_user or not self.gmail_app_password:
            raise ValueError("GMAIL_USER (or SMTP_USER) and GMAIL_APP_PASSWORD must be configured")
        if not self.recipient_email:
            raise ValueError("RECIPIENT_EMAIL must be configured")

        candidates = self._transport_candidates()
        last_exc: Exception | None = None

        for attempt in range(self.max_retries):
            for port, use_ssl in candidates:
                mode = "SMTP_SSL" if use_ssl else "STARTTLS"
                try:
                    self._send_via_transport(msg, port=port, use_ssl=use_ssl)
                    return
                except smtplib.SMTPAuthenticationError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    logger.warning(
                        "SMTP delivery attempt %d/%d via %s %s:%d failed (%s)",
                        attempt + 1,
                        self.max_retries,
                        mode,
                        self.smtp_host,
                        port,
                        exc,
                    )
            if attempt + 1 < self.max_retries and self.retry_backoff_seconds > 0:
                time.sleep(self.retry_backoff_seconds * (attempt + 1))

        assert last_exc is not None
        raise last_exc

    def send_deal_alert(self, deal: FlightDeal) -> None:
        msg = self.build_message(deal)
        logger.info("Sending flight deal alert email: %s", msg["Subject"])
        self._send_mime_message(msg)

    def send_test_email(self) -> None:
        """Send a 0-credit verification email to confirm Gmail SMTP works."""
        msg = MIMEMultipart("alternative")
        msg["Subject"] = "[TEST] Flight Deal Tracker — GitHub Actions SMTP Verification"
        msg["From"] = f"Flight Deal Tracker <{self.gmail_user}>"
        msg["To"] = self.recipient_email
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid()

        text_body = (
            "Flight Deal Tracker SMTP verification succeeded.\n\n"
            f"Recipient: {self.recipient_email}\n"
            f"SMTP Host: {self.smtp_host} (primary port {self.smtp_port})\n"
            "No SerpApi credits were used for this verification email."
        )
        html_body = f"""<!DOCTYPE html>
<html lang="en"><body style="font-family:Arial,sans-serif;color:#0f172a;padding:16px;">
  <div style="max-width:560px;margin:0 auto;border:1px solid #e2e8f0;border-radius:8px;padding:20px;">
    <h2 style="margin-top:0;color:#15803d;">Flight Deal Tracker — SMTP Verification Passed</h2>
    <p>This confirms GitHub Actions can authenticate and deliver flight alert emails via Gmail SMTP.</p>
    <ul>
      <li><strong>Recipient:</strong> {html.escape(self.recipient_email)}</li>
      <li><strong>SMTP Host:</strong> {html.escape(self.smtp_host)} (primary port {self.smtp_port})</li>
      <li><strong>SerpApi credits used:</strong> 0</li>
    </ul>
  </div>
</body></html>"""
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        logger.info(
            "SMTP credential check: user_len=%d user_has_at=%s app_password_len=%d app_password_alnum=%s",
            len(self.gmail_user),
            "@" in self.gmail_user,
            len(self.gmail_app_password),
            self.gmail_app_password.isalnum(),
        )
        logger.info("Sending SMTP verification email to %s", self.recipient_email)
        self._send_mime_message(msg)
