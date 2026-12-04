# Flight Deal Automation Tool (Central Europe & Greece → Thailand & Vietnam)

Automated Python tool that monitors one-way flights from Central Europe & Greece to Thailand and Vietnam during **August 1–7, 2027** via the **SerpApi Google Flights API**, prioritizes direct airline booking links (while allowing configurable trusted OTAs), deduplicates alerts, and sends HTML + plain-text email notifications whenever a ticket drops **strictly below €380** (including 1 checked bag).

It runs purely on the **Python 3.10+ standard library** (no third-party runtime packages required) and includes a **GitHub Actions** workflow so it executes in the cloud automatically every 4 days.

---

## Search Scope & Batching Efficiency

- **Dates:** Every day from `2027-08-01` through `2027-08-07` (7 days)
- **Trip type:** One-way (`type="2"`), currency `EUR`, language `en`
- **Price threshold:** Strictly `< €380` total including 1 checked bag
- **Origins (9 airports in 2 batches):**
  - `europe_central_greece`: `AMS`, `VIE`, `ATH`, `SKG`
  - `germany_hubs`: `FRA`, `MUC`, `BER`, `DUS`, `HAM`
- **Destinations (13 airports in 2 batches):**
  - `thailand`: `BKK`, `DMK`, `HKT`, `CNX`, `USM`, `KBV`, `HDY`
  - `vietnam`: `HAN`, `SGN`, `DAD`, `CXR`, `PQC`, `HPH`

### Two-Step SerpApi Credit Efficiency

1. **Step 1 (Discovery):** Searching 2 origin batches × 2 destination batches × 7 dates uses **28 SerpApi calls per run** instead of 819 single-route queries (**791 credits saved per run**, ~96.6% reduction).
2. **Step 2 (Booking Options):** Follow-up `booking_token` calls run **only** for itineraries whose base fare is under €380 and that have not already been alerted (unless the price dropped by **≥ €10**). Step 2 parses checked luggage fees and filters out options where `base_price + checked_bag_fee >= €380`.

---

## Local Setup

### 1. Create `.env`

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

Required variables:

| Variable | Description |
| --- | --- |
| `SERPAPI_KEY` | Your SerpApi API key (`https://serpapi.com/manage-api-key`) |
| `GMAIL_USER` | Sender Gmail address (alias `SMTP_USER` is also supported) |
| `GMAIL_APP_PASSWORD` | 16-character Gmail App Password (`SMTP_PASSWORD` alias also supported) |
| `RECIPIENT_EMAIL` | Optional override (defaults to `Kristaps.petersons06@gmail.com`) |

### 2. Create a Gmail App Password

Gmail blocks regular account passwords for SMTP. To generate an App Password:

1. Enable **2-Step Verification** on your Google Account.
2. Open **Google Account → Security → App passwords** (`https://myaccount.google.com/apppasswords`).
3. Create an App Password (e.g., named `Flight Deal Tracker`) and paste the 16-character password into `GMAIL_APP_PASSWORD`.

---

## Usage

Run from inside `flight-deal-tracker/`:

### Dry-Run / Credit Estimator (0 API calls, no `.env` required)

```bash
python3 main.py --dry-run
# or:
python3 main.py --estimate-credits
```

### Live Check (Preview Only, No Emails / No State Writes)

```bash
python3 main.py --no-email --verbose
```

### Full Live Check (Sends Gmail Alerts & Updates `seen_deals.json`)

```bash
python3 main.py
```

### Optional CLI Flags

- `--max-price 350` — Override the €380 total threshold (strict `<` comparison)
- `--seen-file path/to/seen.json` — Use a custom deduplication database path
- `--verbose` — Enable debug logging

---

## Customizing `config.py`

All key knobs live at the top of `config.py`:

- `TRUSTED_OTAS` — Edit this allowlist (`Expedia`, `Booking.com`, `Trip.com`, `Agoda`, `Priceline`, `Traveloka`, `Opodo`, `eDreams`) to add or remove third-party agencies. Unknown agencies (e.g., Gotogate, Kiwi.com) are automatically excluded.
- `ORIGIN_BATCHES` / `DESTINATION_BATCHES` — Adjust airport groupings (including splitting the 7-airport `thailand` batch into two smaller batches if needed).
- `MAX_PRICE_EUR` / `MIN_PRICE_DROP_EUR` — Adjust price alert threshold (`380.0`) or re-alert drop threshold (`10.0`).
- `SEARCH_START_DATE` / `SEARCH_END_DATE` — Adjust travel window.

---

## Booking Source Tagging & URLs

Every qualifying booking option is classified and ordered with **Direct Airline** first:

- `Direct from Airline (Recommended)` — Detected via `airline: true` in SerpApi or provider name matching the itinerary's operating/marketing airline.
- `Trusted Third-Party Site (OTA) — Verify baggage & refund rules before paying` — Matched strictly against `TRUSTED_OTAS` (including regional domains like `Expedia.de`).

If both a direct airline option and a cheaper trusted OTA option exist for the same flight, **both** are shown in the email so you can compare fares and baggage rules. When SerpApi returns a POST-only `booking_request` (`post_data`), the primary **"Book Ticket Here"** link safely points to `search_metadata.google_flights_url` rather than a broken GET redirect.

---

## Deduplication Rules

Alerts are stored in `seen_deals.json` keyed by:

```text
(origin, destination, date, airline, flight_numbers)
```

Once an itinerary has been alerted, it will **not** trigger another email unless its price drops by **at least €10** compared to the previously alerted price. Failed SMTP sends are never written to `seen_deals.json` so they are retried automatically on the next run.

---

## Automated Cloud Runs (GitHub Actions)

`.github/workflows/flight_check.yml` is preconfigured to run automatically **every 4 days at 08:00 UTC** (`0 8 */4 * *`, keeping Step 1 usage around ~224 credits/month within SerpApi's 250 free credits) and supports manual runs via **Run workflow** (`workflow_dispatch`) with an optional `dry_run` toggle.

### Setup Steps on GitHub

1. Push the contents of `flight-deal-tracker/` to a private or public GitHub repository.
2. Go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `SERPAPI_KEY`
   - `GMAIL_USER`
   - `GMAIL_APP_PASSWORD`
   - `RECIPIENT_EMAIL` *(optional; defaults to `Kristaps.petersons06@gmail.com`)*
3. Ensure **Settings → Actions → General → Workflow permissions** allows **Read and write permissions** (the workflow also declares `permissions: contents: write`) so it can commit updates to `seen_deals.json`.
4. Trigger a manual test run under **Actions → Flight Deal Checker → Run workflow** (set `dry_run: true` first to verify everything safely).

---

## Running Unit Tests

Using Python's built-in `unittest`:

```bash
python3 -m unittest discover -s tests -v
```

Or with `pytest`:

```bash
PYTHONPATH=. pytest -v
```
