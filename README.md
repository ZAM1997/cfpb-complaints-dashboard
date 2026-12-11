# Consumer Complaints Dashboard: a self-updating report

[![tests](https://github.com/ZAM1997/cfpb-complaints-dashboard/actions/workflows/tests.yml/badge.svg)](https://github.com/ZAM1997/cfpb-complaints-dashboard/actions/workflows/tests.yml)
[![refresh](https://github.com/ZAM1997/cfpb-complaints-dashboard/actions/workflows/refresh.yml/badge.svg)](https://github.com/ZAM1997/cfpb-complaints-dashboard/actions/workflows/refresh.yml)

**[View the live dashboard](https://lookerstudio.google.com/reporting/2b42b74c-ed79-4d9d-bf07-f02725faddb5/page/p_awdia0r39d)** (Looker Studio, no sign-in needed)

A dashboard that refreshes itself every week. It replaces the routine of downloading a public dataset, cleaning it by hand, rebuilding the same charts, and hoping nothing broke along the way.

## Dashboard Images
<img src="docs/CFPB_dashboard_page_1.png" alt="Description" width="50%">
<img src="docs/CFPB_dashboard_page_2.png" alt="Description" width="50%">
<img src="docs/CFPB_dashboard_page_3.png" alt="Description" width="50%">

**Contents:** [Overview](#overview) · [Reading the dashboard](#reading-the-dashboard) · [Run it yourself](#run-it-yourself) · [How the code works](#how-the-code-works) · [Automation](#automation-github-actions) · [Tests](#tests) · [FAQ](#faq) · [Limitations](#known-limitations-and-next-steps)

---

## Overview

### The problem

Teams that report on recurring data (complaints, tickets, orders, loans) often rebuild the same report by hand every month. It is slow, easy to get wrong, and nobody notices when the source data changes shape.

### What this does

1. **Fetches** 24 months of consumer-complaint data for banking products from the public CFPB Consumer Complaint Database, one month at a time.
2. **Checks the data** before publishing: required columns, duplicate IDs, unreadable dates, a minimum row count, and data freshness. If a check fails, the run fails loudly and the dashboard keeps showing the last good data.
3. **Builds small summary tables**: monthly complaints by product (with timely-response and relief rates), top issues, and complaints by state.
4. **Publishes** the tables to a Google Sheet, which the Looker Studio dashboard reads.
5. **Runs on a schedule** with GitHub Actions (every Monday), and writes a run log so you can see when the data was last refreshed.

```
CFPB public API ──> Python pipeline ──> data quality checks ──> Google Sheet ──> Looker Studio dashboard
                    (GitHub Actions, weekly)        └─ fail loudly if something looks wrong
```

### Design choices worth knowing

- **No company-level view and no complaint narratives.** The pipeline drops company names, ZIP codes, and free-text narratives. That keeps the data small, avoids personal text, and avoids unfair company comparisons.
- **Month-by-month downloads.** Each request covers one month, so a long history does not depend on one very large export.
- **Fail loudly, publish only good data.** Checks run before anything is written to the Sheet.
- **Tested.** Date parsing, cleaning, checks, fetching, and aggregation have unit tests that run on every push.

---

## Reading the dashboard

- **Scorecards (top):** complaints in the latest full month, the timely-response rate, and the share closed with relief.
- **Trend by month:** complaint volume over time, split by product. Use it to spot spikes and seasonality, not to compare precise values.
- **Top issues:** the most common complaint issues for each product over the last 12 months. Use the product filter to switch products.
- **Complaints by state:** where complaints come from over the last 12 months. States with more people naturally have more complaints, so treat this as volume, not a ranking of how good or bad a state is.
- **Data last refreshed:** shows when the pipeline last ran successfully. If it is more than about two weeks old, something has failed (see the Actions tab).

| Metric | Meaning |
|---|---|
| Complaints | Number of complaints received in the month (or period shown) |
| Timely response % | Share of complaints where the company's response was marked timely |
| Relief % | Share of complaints closed with monetary or non-monetary relief ("closed with explanation" and "in progress" do not count as relief) |

**Reading it with care:**

- **Complete months only.** The current month is left out so trend lines do not drop at the end.
- **Recent months can rise.** Companies have up to 15 days to respond, so the latest full month can be revised upward as complaints are published.
- **Counts are not adjusted** for population or company size, so they are not a fair measure of quality.
- **Complaints are consumer-reported and unverified,** so they show what people reported, not proven wrongdoing.

---

## Run it yourself

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q
python src/pipeline.py --months 3 --local            # writes CSVs to output/
```

Options: `--months N` (history to load), `--csv FILE` (use a downloaded file instead of the API), `--local` (write CSVs instead of publishing). To publish to your own Google Sheet, see [docs/SETUP.md](docs/SETUP.md).

```
src/pipeline.py              fetch → clean → check → aggregate → publish
tests/test_pipeline.py       unit tests
.github/workflows/           weekly refresh + tests on every push
docs/SETUP.md                one-time Google Sheet and GitHub secrets setup
```

---

## How the code works

Everything lives in `src/pipeline.py`. One script, one job: **get complaint data, make sure it is trustworthy, summarize it, and hand it to the dashboard.**

```
main()
 ├─ fetch_complaints()      download one month at a time from the CFPB
 │    └─ fetch_month()      one HTTP request, one month
 ├─ clean()                 fix types, remove duplicates, add helper columns
 ├─ run_checks()            stop the run if anything looks wrong
 ├─ build_tables()          four small summary tables
 └─ publish_to_sheets()     overwrite the worksheets (or write_local() for CSVs)
```

Checks run **before** publishing, so bad data never reaches the Google Sheet and the dashboard keeps showing the last good version.

### 1. Configuration (top of the file)

| Constant | What it does | Why |
|---|---|---|
| `API_URL` | The CFPB search endpoint | One place to change if the API moves |
| `PRODUCTS` | Which banking products to download | Credit reporting is left out because it is huge and would dominate every chart. Names must match the CFPB's labels exactly |
| `MONTHS_BACK` | How much history (24 months) | Enough for trends without huge downloads |
| `MIN_ROWS`, `MAX_DUPLICATE_SHARE`, `MAX_DATA_AGE_DAYS` | Thresholds for the data checks | Tripwires: values outside them mean something broke |
| `KEEP_COLUMNS` | The only columns kept | Drops company names, ZIP codes, and narratives on purpose |
| `RELIEF_RESPONSES` | Company responses that count as "relief" | Defines the Relief % metric in one place |

### 2. Small helpers

- **`normalize_column("Timely response?")` → `"timely_response"`.** Lowercases a header and replaces anything that is not a letter or number with an underscore, so every column has a predictable name.
- **`month_start(months_back)`.** The first day of the month N months ago.

### 3. Fetching the data

- **`month_windows(months_back)`** builds one date window per month, such as `("2026-10-01", "2026-11-01")`. Each window ends on the first day of the next month, so neighbouring windows overlap by a day whether the API treats its max date as inclusive or exclusive. The duplicates this creates are removed later.
- **`_make_session()`** creates a `requests.Session` that retries temporary errors (429, 500, 502, 503, 504) up to 4 times with growing pauses, and identifies itself with a `User-Agent` header.
- **`fetch_month()`** makes one request with these parameters: `format=csv` (a CSV export, not JSON), `no_aggs=true` (skip summary counts), `field=all`, `date_received_min` / `date_received_max` (the month window), and one repeated `product=` entry per product. It guards against three failures: a non-OK status raises an error that includes the HTTP code and the start of the response body, a JSON response raises a clear error, and an empty body returns an empty table (normal for a month with no complaints).
- **`fetch_complaints()`** loops over the windows, calls `fetch_month` for each, pauses a second between calls to be polite to a public API, and joins the results.

*Why month by month?* A single 24-month request failed with an HTTP 400 on GitHub Actions even though a 3-month request worked locally, which pointed to a limit on very large exports. Month-sized requests are small and easy to retry.

### 4. Reading a CSV

**`read_complaints_csv()`** uses `pandas.read_csv` with `usecols` set to only the columns in `KEEP_COLUMNS`, so narratives and company names are never loaded. It reads everything as text (`dtype=str`) so pandas does not guess types wrongly (for example, turning IDs into floats), and types are converted deliberately later. The same function reads the live export or a file passed with `--csv`.

### 5. Parsing dates

**`parse_dates()`** exists because the API returns dates either as plain dates (`2026-11-20`) or as timestamps with a timezone (`2026-11-20T00:00:00-05:00`), and mixing them crashed an earlier version. It keeps the **first 10 characters** (`YYYY-MM-DD`), so the calendar date is exactly what the source says. A complaint stamped 11:30 pm on September 30 stays in September instead of rolling into October because of a timezone conversion. Other formats fall back to pandas' flexible parser, and anything still unreadable becomes `NaT` and is counted as a bad date.

### 6. Cleaning

**`clean()`** returns the cleaned table plus a stats dictionary:

1. **Check the columns exist.** A missing column means the CFPB changed its format, so it raises `DataQualityError` immediately.
2. **Parse dates**, count the rows that could not be read, and drop them.
3. **Remove duplicate complaint IDs** and count them. (The overlapping month windows create a few on purpose.)
4. **Fill blanks with "Unknown"** in text columns so grouping never loses rows.
5. **Add helper columns:** `month` (the first day of each complaint's month, the grouping key for trends), `timely` (`True` when "Timely response?" is "Yes"), and `got_relief` (`True` when the company response is a relief outcome).

### 7. Data checks

**`run_checks()`** stops the run if the data looks wrong:

| Check | Failure means |
|---|---|
| Fewer than `MIN_ROWS` rows | The download was empty or the filter broke |
| Too many duplicate IDs | The source or the overlapping windows misbehaved |
| More than 1% unreadable dates | The date format changed |
| Newest complaint older than `MAX_DATA_AGE_DAYS` | The source stopped updating, or only old data came back |
| Fewer than 2 products | The product filter silently broke |

A failed check raises `DataQualityError`. The bottom of the file catches it and exits with status code 2, which GitHub Actions treats as a failed run, so the run shows red and nothing is published.

### 8. Summary tables

**`build_tables()`** first drops the current partial month, then builds four tables:

| Table | Contents |
|---|---|
| `monthly_by_product` | Complaints, timely %, and relief % per month and product. `timely` and `got_relief` are True/False columns, so their mean is the share that is True |
| `top_issues_12m` | The top issues per product over the last 12 months |
| `by_state_12m` | Complaints and relief % by state over the last 12 months |
| `run_log` | One row per run: UTC timestamp, rows fetched, duplicates removed, bad dates, rows used, date range, and "passed". The dashboard shows it as "Data last refreshed" |

Months are written as `YYYY-MM-DD` text and percentages are rounded to 4 decimals so Google Sheets and Looker Studio read them cleanly.

### 9. Publishing

- **`write_local()`** writes each table to `output/<name>.csv`, for testing without any Google setup.
- **`publish_to_sheets()`** logs in with a Google **service account** (a robot identity) using a key held in a GitHub secret, so it never touches the repo. It opens the Sheet by ID (the Sheet must be shared with the service account's email as Editor), then for each table finds or creates the worksheet, clears it, and writes the header plus rows. `raw=False` makes Sheets parse values as if typed by a person, so dates become real dates and numbers become numbers. Missing values are swapped for blanks because Sheets cannot receive `NaN`.

### 10. Entry point

**`main()`** parses the options (`--months`, `--csv`, `--local`) and runs load → clean → check → build tables → publish. If the two environment variables (`GOOGLE_CREDENTIALS`, `SHEET_ID`) are missing, or `--local` is set, it writes local files instead of touching Google. Data check failures exit with code 2; other crashes surface as normal Python errors.

---

## Automation (GitHub Actions)

**`refresh.yml`** (weekly refresh):

- `cron: "0 12 * * 1"` runs it Mondays at 12:00 UTC, and `workflow_dispatch` adds a manual "Run workflow" button.
- `permissions: contents: read` gives the job the least access it needs, and `concurrency` stops two refreshes from running at once.
- Steps: check out the code, install Python 3.12 (with pip caching), install `requirements.txt`, and run the pipeline with the two secrets passed in as environment variables.

**`tests.yml`** runs `pytest` on every push and pull request.

---

## Tests

The tests use small synthetic CSVs shaped like the real export, so they run in under a second with no internet. They cover:

- column-name normalization, and that unneeded columns (company, narrative) are dropped
- date parsing, including timezone-aware timestamps and the September-30 edge case
- cleaning: duplicates and bad dates are counted and removed
- every data check, both passing and failing
- the aggregation math on hand-checked numbers, and that the partial month is excluded
- the month windows, and fetching with a fake session: one request per month, results combined, and clear errors on HTTP failures

The first version passed its tests but failed on real data, because the test data used plain dates while the API returns timestamps with timezones. That case is now a permanent test.

---

## FAQ

**How do you know the data is right?** The data checks, the unit tests, and the run log shown on the dashboard.

**What happens if the API changes?** A missing column or a format change fails a check, the run goes red, and the dashboard keeps the last good data. Usually only `fetch_month()` and `read_complaints_csv()` need updating.

**Why Google Sheets in the middle?** It is free, Looker Studio reads it natively, and anyone can inspect the data. For larger data, BigQuery or a warehouse would be the next step.

**Why no company-level view?** Raw counts are unfair without adjusting for company size, and company names add risk without adding insight for this use case.

---

## Known limitations and next steps

- Publishing clears each worksheet before rewriting it, so a failure partway through a write could leave a worksheet empty until the next run.
- Only five banking products are included. The list is set in `PRODUCTS` at the top of `src/pipeline.py`.
- Possible next steps: alerting when a scheduled run fails, storing history so month-over-month revisions can be tracked, and normalizing counts by population.

## Data source

[CFPB Consumer Complaint Database](https://www.consumerfinance.gov/data-research/consumer-complaints/), public data from the U.S. Consumer Financial Protection Bureau. This is an independent personal project and is not affiliated with or endorsed by the CFPB.

## Tools

Python (pandas, requests, gspread), GitHub Actions, Google Sheets, Looker Studio, pytest.